"""Золотой корпус Фазы F.2 (OWN-01..06, backend): ПДн, цензура, нейминг, гейты.

Автономный сьют без сети, БД и вызовов DeepSeek (дельта llm_budget = 0).
PDF/OCR-проверки аккуратно пропускаются в лёгком CI без PyMuPDF/tesseract.

Запуск: `docker compose exec -T backend python -m tests.test_f2_golden_corpus`
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

import mai_common.naming_core as naming_core  # noqa: E402
import mai_common.privacy_core as privacy_core  # noqa: E402
import mai_common.title_quality as title_quality  # noqa: E402
from app.services import (  # noqa: E402
    binary_sanitizer,
    censorship,
    downloads,
    extractors,
    material_naming,
    privacy,
    public_sanitize,
    ugc_audit,
    ugc_pipeline,
    ugc_validation,
    vision,
)
from app.services.binary_sanitizer import sanitize_binary  # noqa: E402

_DEJAVU_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _has_fitz() -> bool:
    try:
        binary_sanitizer._import_pymupdf()
        return True
    except ImportError:
        return False


def _has_tesseract() -> bool:
    try:
        binary_sanitizer._import_pytesseract()
        return bool(shutil.which("tesseract"))
    except ImportError:
        return False


# --- 1. Анти-ложные замазки (OWN-01, PII-001, PII-010, UX-007) ----------------


def test_anti_false_redactions_golden_corpus() -> None:
    title_page = (
        "МОСКОВСКИЙ АВИАЦИОННЫЙ ИНСТИТУТ\n"
        "Институт № 3 «Системы управления, информатика и электроэнергетика»\n"
        "Вычислительные машины, комплексы, системы и сети\n"
        'Курсовая работа на тему: «Игровая программа "Змейка"»\n'
    )
    mpi_plot = (
        "Количество МР!-процессов\n"
        "Идеальное S = p\n"
        "Идеальная E = 100%\n"
        "Стоимость Cp\n"
        "Последовательный\n"
        "Релаксация\n"
        "Сходимость\n"
        "Прочее\n"
    )
    slides_and_notes = (
        "Тригонометрическая и показательная формы\n"
        "Цели и задачи\n"
        "Тенденции и принципы проектирования\n"
        "Требования к оформлению\n"
        "Выкладки по дискретной математике\n"
    )
    gost_and_history = (
        "Формат А4\nМасштаб 1:1\nЛит.\nЛистов 12\nРазраб.\nПров.\n"
        "Эпоха Петра Великого и Екатерины Второй, восстание Емельяна Пугачева и спор с Романовыми.\n"
    )
    biblio = (
        "Список литературы\n"
        "1. Левитский В.С. Машиностроительное черчение. — М.: Высшая школа, 2018. — С. 120.\n"
        "2. Ермакова В.А. Методическое пособие. — М.: МАИ, 2021. — С. 45.\n"
    )

    for label, sample in (
        ("title_page", title_page),
        ("mpi_plot", mpi_plot),
        ("slides_and_notes", slides_and_notes),
        ("gost_and_history", gost_and_history),
        ("biblio", biblio),
    ):
        ctx = privacy_core.SanitizeContext(body_mode=True, page_index=4 if label == "biblio" else 0)
        cleaned = privacy.sanitize_text(sample, strict=True, body_mode=True, context=ctx)
        assert privacy.REDACTED not in cleaned, f"{label}: ложная замазка -> {cleaned!r}"
        assert cleaned == sample, f"{label}: искажён текст -> {cleaned!r}"
        assert privacy.residual_pii(sample, body_mode=True) == [], f"{label}: ложный residual_pii"

    # Многострочный SanitizeContext: преподаватель защищён, студент вырезан
    ctx_multi = privacy_core.SanitizeContext(body_mode=True)
    line_t1 = privacy.sanitize_text("Преподаватель:", strict=True, body_mode=True, context=ctx_multi)
    line_t2 = privacy.sanitize_text("Ушаков И.В.", strict=True, body_mode=True, context=ctx_multi)
    assert line_t1 == "Преподаватель:" and line_t2 == "Ушаков И.В.", (line_t1, line_t2)
    assert privacy.residual_pii("Преподаватель:\nУшаков И.В.", body_mode=True) == []

    line_s1 = privacy.sanitize_text("Выполнил:", strict=True, body_mode=True, context=ctx_multi)
    line_s2 = privacy.sanitize_text("Иванов И.И.", strict=True, body_mode=True, context=ctx_multi)
    assert line_s1 == privacy.REDACTED and "Иванов" not in line_s2, (line_s1, line_s2)

    assert "Профессор Иванов И.И." in privacy.sanitize_text("Профессор Иванов И.И.", strict=True, body_mode=True)

    # Challenger: А. С. Пушкин, 220В в заголовке, Список литературы на page_index=0
    assert privacy.sanitize_text("А. С. Пушкин", strict=True) == "А. С. Пушкин"
    assert privacy.sanitize_title("А. С. Пушкин") == "А. С. Пушкин"
    assert privacy.sanitize_title("Напряжение 220В в сети") == "Напряжение 220В в сети"
    bib_p0 = "Список литературы\n1. Иванов И.И. Вычислительная математика. — М.: Наука, 2020. — 320 с."
    ctx_p0 = privacy_core.SanitizeContext(body_mode=True, page_index=0)
    assert privacy.sanitize_text(bib_p0, strict=True, body_mode=True, context=ctx_p0) == bib_p0
    assert privacy.residual_pii(bib_p0, body_mode=True) == []

    # Союз «и» между двумя терминами vs между двумя фамилиями
    assert privacy.sanitize_title("Тригонометрическая и показательная формы") == "Тригонометрическая и показательная формы"
    r_m = privacy.sanitize_text("Рябинин и Мазурина", strict=True)
    assert "Рябинин" not in r_m and "Мазурина" not in r_m, r_m

    # UX-007: download_filename не отрезает первое слово
    mat = SimpleNamespace(
        title="Тенденции и принципы проектирования",
        discipline="Информатика",
        type="lecture",
        course=2,
        tags=["scraper"],
    )
    fobj = SimpleNamespace(filename="lec1.pdf", mime_type="application/pdf")
    dl_name, ext = downloads.build_public_download_filename(mat, fobj)
    assert ext == "pdf" and dl_name.startswith("Тенденции"), dl_name

    # Инвариант W1-01a (body_mode=False)
    assert privacy.residual_pii("Марков") == ["person"]
    assert "Карпов" not in privacy.sanitize_text("Карпов")


# --- 2. Детекция ПДн и секретов (OWN-02, PII-002..009, CORE-103, UX-004) ----


def test_pii_leaks_and_secrets_redacted() -> None:
    # _Бадрихин, нумерованные склейки, латинские OCR-инициалы, длинная строка >80 симв.
    leaks = [
        ("_Бадрихин П. А.", ("Бадрихин",)),
        ("1Агафонов Давид Алексеевич", ("Агафонов", "Давид")),
        ("3Бабиан", ("Бабиан",)),
        ("Иванов A.A.", ("Иванов",)),
        ("Петров E. А.", ("Петров",)),
        ("H. П. Сидоров", ("Сидоров",)),
        (
            "* Воронко: выполнен вариант 3 вместо назначенного по журналу варианта 2, "
            "так как студент не успел сдать первую часть работы вовремя.",
            ("Воронко",),
        ),
        ("* Воронко: " + ("x" * 90), ("Воронко",)),
        ("1Агафонов П.А. " + ("выполнил лабораторную работу по курсу физика " * 2), ("Агафонов",)),
    ]
    for sample, forbidden in leaks:
        cleaned = privacy.sanitize_text(sample, strict=True)
        for tok in forbidden:
            assert tok not in cleaned, f"утечка {tok!r} в {sample!r} -> {cleaned!r}"
    assert "person" in privacy.residual_pii("* Воронко: " + ("x" * 90))
    assert "person" in privacy.residual_pii("1Агафонов П.А. " + ("выполнил лабораторную работу по курсу физика " * 2))

    # CORE-103: преподаватель + хвост студента в одной строке
    core103 = "Проверил: доцент Смирнов А.В.   Выполнил: студент Петров И.И."
    assert "person" in privacy.residual_pii(core103)
    cleaned103 = privacy.sanitize_text(core103, strict=True)
    assert "Смирнов А.В." in cleaned103 and "Петров" not in cleaned103, cleaned103
    assert privacy.residual_pii(cleaned103) == [], cleaned103

    # Группы МАИ с OCR-подменами и без задевания единиц измерения
    for grp in ("МЗО-109БЗ-25", "Н30-109БП-25", "30-111БВ-25", "430-105 6Д-25", "МЗО 111БВ 25"):
        assert "group" in privacy.residual_pii(grp), f"не поймана группа: {grp}"
        assert grp not in privacy.sanitize_text(grp, strict=True), grp
    units = "Напряжение 220В, 380V, 100К"
    assert privacy.sanitize_text(units, strict=True) == units

    # 2-словные ФИО и CamelCase
    assert "Семенова" not in privacy.sanitize_title("Отчёт Семенова Любовь")
    assert "Арина" not in (public_sanitize.sanitize_vision_summary("Конспект подготовила Гривцова Арина") or "")
    camel = privacy.sanitize_title("ИвченкоМатвей lr4 prez")
    assert "Ивченко" not in camel and "Матвей" not in camel, camel

    # Локальные пути ОС и секреты
    path_samples = (
        r"Ошибка в C:\Users\vitos\labs\main.py",
        "Скрипт /home/vitos/Studying/lab1.py",
        "vitos@pop:~/labs$ python3 run.py",
    )
    for p_str in path_samples:
        assert "local_path" in privacy.residual_pii(p_str), p_str
        masked_p = privacy.mask_local_paths(p_str)
        assert "vitos" not in masked_p, masked_p

    secret_samples = (
        "api_key='4bPbjJshpACAq3bvhyOT'",
        "token = 'sk-proj-abcdefghijklmnopqrstuvwxyz1234'",
        "GH = 'ghp_1234567890abcdef1234567890abcdef1234'",
    )
    for s_str in secret_samples:
        assert "secret" in privacy.residual_pii(s_str), s_str
        masked_s = privacy.mask_secrets(s_str)
        assert "4bPbjJshpACAq3bvhyOT" not in masked_s
        assert "sk-proj-" not in masked_s
        assert "ghp_1234567890" not in masked_s

    # Санитайзер кода и .ipynb с api_key и локальным путём
    py_code = b'api_key = "4bPbjJshpACAq3bvhyOT"\npath = "/home/vitos/Studying/lab1.py"\nprint(2 + 2)\n'
    py_res = sanitize_binary(py_code, filename="lab1.py", anonymous=True)
    assert py_res.ok and py_res.clean_bytes is not None
    py_txt = py_res.clean_bytes.decode("utf-8")
    assert "4bPbjJshpACAq3bvhyOT" not in py_txt and "vitos" not in py_txt and "print(2 + 2)" in py_txt

    nb_bytes = json.dumps({
        "nbformat": 4, "nbformat_minor": 5, "metadata": {},
        "cells": [{"cell_type": "code", "metadata": {}, "outputs": [], "source": [
            "TOKEN = 'ghp_1234567890abcdef1234567890abcdef1234'\n",
            "x = 'vitos@pop:~/labs$'\n",
        ]}],
    }).encode("utf-8")
    nb_res = sanitize_binary(nb_bytes, filename="nb.ipynb", anonymous=True)
    assert nb_res.ok and nb_res.clean_bytes is not None
    nb_txt = nb_res.clean_bytes.decode("utf-8")
    assert "ghp_1234567890" not in nb_txt and "vitos" not in nb_txt


# --- 3. CORE-106 (OOXML/SVG) и PII-008 (гибридный PDF) ----------------------


def test_ooxml_svg_and_hybrid_pdf() -> None:
    # XLSX: oddHeader, строковые формулы, drawings, charts
    x_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    xlsx_buf = io.BytesIO()
    with zipfile.ZipFile(xlsx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook xmlns="{x_ns}"><sheets><sheet name="S1" sheetId="1"/></sheets></workbook>')
        zf.writestr("xl/sharedStrings.xml", f'<sst xmlns="{x_ns}"><si><t>Метод Гаусса</t></si></sst>')
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{x_ns}"><sheetData>'
            '<row r="1"><c r="A1" t="str"><f>"Автор"</f><v>Иванов И.И. +7 999 111 22 33</v></c></row>'
            '<row r="2"><c r="A2" t="str"><f>"Выполнил Сидоров И.И."</f><v>Выполнил Сидоров И.И.</v></c></row>'
            '</sheetData><headerFooter><oddHeader>Студент М8О-211Б-23</oddHeader></headerFooter></worksheet>',
        )
        zf.writestr("xl/drawings/drawing1.xml", f'<xdr:wsDr xmlns:a="{a_ns}" xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"><a:p><a:r><a:t>leak@gmail.com</a:t></a:r></a:p></xdr:wsDr>')
        zf.writestr("xl/charts/chart1.xml", f'<c:chartSpace xmlns:a="{a_ns}" xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><a:p><a:r><a:t>+7 999 555 66 77</a:t></a:r></a:p></c:chartSpace>')
    x_res = sanitize_binary(xlsx_buf.getvalue(), filename="calc.xlsx", anonymous=True)
    assert x_res.ok and x_res.clean_bytes is not None, x_res
    with zipfile.ZipFile(io.BytesIO(x_res.clean_bytes)) as zf:
        s1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        dr = zf.read("xl/drawings/drawing1.xml").decode("utf-8")
        ch = zf.read("xl/charts/chart1.xml").decode("utf-8")
        for secret in ("М8О-211Б-23", "111 22 33", "Сидоров", "leak@gmail.com", "555 66 77"):
            assert secret not in s1 + dr + ch, f"утечка {secret!r} в XLSX"
    assert privacy.residual_pii(extractors.extract_xlsx_text(x_res.clean_bytes), body_mode=True) == []

    # DOCX: diagrams, charts, /media/*.svg (CORE-106)
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", f'<w:document xmlns:w="{w_ns}"><w:body><w:p><w:r><w:t>Закон Ома</w:t></w:r></w:p></w:body></w:document>')
        zf.writestr("word/diagrams/data1.xml", f'<dgm:dataModel xmlns:a="{a_ns}" xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram"><a:p><a:r><a:t>М8О-307Б-22</a:t></a:r></a:p></dgm:dataModel>')
        zf.writestr("word/charts/chart1.xml", f'<c:chartSpace xmlns:a="{a_ns}" xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><a:p><a:r><a:t>petrov@mail.ru</a:t></a:r></a:p></c:chartSpace>')
        zf.writestr(
            "word/media/diagram.svg",
            '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script>'
            '<text onclick="evil()">Студент Иванов И.И. М8О-307Б-22</text></svg>',
        )
    d_res = sanitize_binary(docx_buf.getvalue(), filename="doc.docx", anonymous=True)
    assert d_res.ok and d_res.clean_bytes is not None, d_res
    with zipfile.ZipFile(io.BytesIO(d_res.clean_bytes)) as zf:
        all_xml = (
            zf.read("word/diagrams/data1.xml").decode("utf-8")
            + zf.read("word/charts/chart1.xml").decode("utf-8")
            + zf.read("word/media/diagram.svg").decode("utf-8")
        )
        for bad in ("М8О-307Б-22", "petrov@mail.ru", "<script", "onclick="):
            assert bad not in all_xml, f"утечка {bad!r} в DOCX/SVG"

    # PII-008: Гибридный PDF (векторный текст стр.1 + скан с ПДн на стр.2)
    if not (_has_fitz() and _has_tesseract()):
        print("     SKIP hybrid_pdf: PyMuPDF/tesseract недоступны")
        return
    from PIL import Image, ImageDraw, ImageFont

    fitz = binary_sanitizer._import_pymupdf()
    pytesseract = binary_sanitizer._import_pytesseract()
    img = Image.new("RGB", (900, 300), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(_DEJAVU_FONT, 28) if Path(_DEJAVU_FONT).is_file() else ImageFont.load_default()
    draw.text((30, 50), "Закон Ома и метод Гаусса", fill=(0, 0, 0), font=font)
    draw.text((30, 130), "Email: hybrid.leak@gmail.com", fill=(0, 0, 0), font=font)
    draw.text((30, 200), "Phone: +7 999 444 55 66", fill=(0, 0, 0), font=font)
    ibuf = io.BytesIO()
    img.save(ibuf, format="PNG")

    doc = fitz.open()
    fkw = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT} if Path(_DEJAVU_FONT).is_file() else {}
    p1 = doc.new_page()
    p1.insert_text((50, 72), "Лекция 1. Преобразование Фурье и дифференциальные уравнения в частных производных.", fontsize=12, **fkw)
    p2 = doc.new_page(width=595, height=300)
    p2.insert_image(p2.rect, stream=ibuf.getvalue())
    pdf_bytes = doc.tobytes()
    doc.close()

    h_res = sanitize_binary(pdf_bytes, filename="hybrid.pdf", anonymous=True)
    assert h_res.ok and h_res.clean_bytes is not None, h_res
    cdoc = fitz.open(stream=h_res.clean_bytes, filetype="pdf")
    try:
        assert "Фурье" in cdoc[0].get_text("text")
        pix = cdoc[1].get_pixmap(dpi=150)
        with Image.open(io.BytesIO(pix.tobytes("png"))) as pimg:
            ocr = pytesseract.image_to_string(pimg.convert("L"), lang="rus+eng", timeout=30)
            assert "hybrid.leak@gmail.com" not in ocr and "444 55 66" not in ocr, ocr
    finally:
        cdoc.close()

    # Многострочный BinarySanitizer (векторный PDF + PIL image): Преподаватель:\nУшаков И.В. vs Выполнил:\nИванов И.И.
    ml_doc = fitz.open()
    ml_page = ml_doc.new_page()
    for idx_l, line_txt in enumerate(("Лабораторная работа по физике. Закон Ома и метод Гаусса.", "Преподаватель:", "Ушаков И.В.", "Выполнил:", "Иванов И.И.")):
        ml_page.insert_text((50, 72 + idx_l * 24), line_txt, fontsize=12, **fkw)
    ml_pdf = ml_doc.tobytes()
    ml_doc.close()
    ml_res = sanitize_binary(ml_pdf, filename="multiline.pdf", anonymous=True)
    assert ml_res.ok and ml_res.status == "clean" and ml_res.clean_bytes is not None, ml_res
    ml_cdoc = fitz.open(stream=ml_res.clean_bytes, filetype="pdf")
    try:
        ml_txt = "\n".join(p.get_text("text") or "" for p in ml_cdoc)
        assert "Ушаков" in ml_txt and "Иванов" not in ml_txt, ml_txt
        assert privacy.residual_pii(ml_txt, body_mode=True) == [], ml_txt
    finally:
        ml_cdoc.close()

    ml_img = Image.new("RGB", (900, 260), (255, 255, 255))
    ml_draw = ImageDraw.Draw(ml_img)
    for idx_l, line_txt in enumerate(("Лабораторная работа. Закон Ома.", "Преподаватель:", "Ушаков И.В.", "Выполнил:", "Иванов И.И.")):
        ml_draw.text((40, 24 + idx_l * 40), line_txt, fill=(0, 0, 0), font=font)
    ml_ibuf = io.BytesIO()
    ml_img.save(ml_ibuf, format="PNG")
    ml_img_res = sanitize_binary(ml_ibuf.getvalue(), filename="multiline.png", anonymous=True)
    assert ml_img_res.ok and ml_img_res.status == "clean" and ml_img_res.clean_bytes is not None, ml_img_res
    with Image.open(io.BytesIO(ml_img_res.clean_bytes)) as ml_cimg:
        ml_ocr = pytesseract.image_to_string(ml_cimg.convert("L"), lang="rus+eng", timeout=30)
        assert "Ушаков" in ml_ocr and "Иванов" not in ml_ocr, ml_ocr
        ml_ocr_lines = "\n".join(line for line in ml_ocr.splitlines() if line.strip())
        assert privacy.residual_pii(ml_ocr_lines, body_mode=True) == [], ml_ocr


# --- 4. Цензура и UGC-вход (CORE-105, PEN-005, CAT-007) -----------------------


def test_censorship_homoglyph_domains_and_ugc_gates() -> None:
    # CORE-105: голые гомоглифные домены
    for bad_dom in ("pоrnhub.com/video", "1хbet.com", "mаi.ru/?to=https://evil.com"):
        v = censorship.check_text(bad_dom)
        links = censorship.classify_links(bad_dom)
        assert v.action != censorship.ACTION_ALLOW, (bad_dom, v)
        assert not links["safe"] and (links["blocked"] or links["suspicious"]), (bad_dom, links)

    # PEN-005: UTF-8 граница на 1024-м байте (2-байтный кириллический символ разрезан пополам)
    prefix = b"a" * 1023 + "я".encode("utf-8") + b" tail text"
    assert len(prefix[:1024]) == 1024
    assert ugc_validation.detect_kind_from_head(prefix[:1024], io.BytesIO(prefix), "note.txt") == ugc_validation.KIND_TXT
    assert ugc_validation.detect_kind(prefix, "note.txt") == ugc_validation.KIND_TXT
    assert ugc_validation.detect_kind(prefix[:1024], "note.txt") == ugc_validation.KIND_TXT

    class _NoDb:
        def __getattr__(self, name):  # noqa: ANN001
            raise AssertionError(f"db.{name} не должен вызываться")

    # PEN-005: обсценный .txt, разрыв UTF-8 на 262 144-м байте и CAT-007 CJK-мусор -> 422 до БД/MinIO
    bad_txt = ("Конспект лекций по физике. Законы сохранения, механика и электродинамика.\n" * 4 + "бллять " * 5).encode("utf-8")
    head_262k = "Конспект лекций по физике, бллять! ".encode("utf-8")
    split_262k = head_262k + (b"a" * (262_143 - len(head_262k))) + "я".encode("utf-8") + b" tail"
    cjk_txt = ("一二三四五六七八九十" * 6000).encode("utf-8")
    for fname, payload in (("bad.txt", bad_txt), ("split_256k.txt", split_262k), ("corrupt.txt", cjk_txt)):
        try:
            asyncio.run(
                ugc_pipeline.ingest_ugc(
                    _NoDb(),
                    title="Конспект по физике",
                    description="Учебный материал",
                    files=[ugc_pipeline.UgcFile(filename=fname, data=payload, content_type="text/plain")],
                    uploader_kind="web",
                )
            )
            raise AssertionError(f"ожидался UgcRejected 422 для {fname}")
        except ugc_validation.UgcRejected as exc:
            assert exc.status_code == 422, (fname, exc.status_code, exc.detail)


# --- 5. Нейминг, CJK-защита (id=1186) и гейты учебности (OWN-03, OWN-06) -----


def test_naming_cjk_and_educational_gates() -> None:
    bad_titles = (
        "titlepage",
        "Add your files",
        "Untitled (1)",
        "Описание изображения (DeepSeek Vision)",
        "new_subject",
        "ИвченкоМатвей lr4 prez",
        "Курсовая работа 6",
        "Лекции (№84)",
        "у меня вот такое есть",
        "народ, что думаете по этой лабе?",
        "raport chm kp",
    )
    for t in bad_titles:
        assert (
            naming_core.is_noise_title(t)
            or naming_core.is_generic_title(t)
            or naming_core.is_chat_phrase_title(t)
            or material_naming.needs_naming(t, "Учебный материал")
        ), f"мусорный заголовок не пойман: {t!r}"

    for good_t in ("Python для инженеров", "JavaScript и TypeScript в веб-разработке", "Дифференциальные уравнения"):
        assert not naming_core.is_noise_title(good_t), good_t
        assert not naming_core.is_generic_title(good_t), good_t

    # Глифы и LaTeX-артефакты
    dirty_glyph = "/guillemotleft.cyrДискретный анализ/guillemotright.cyr\\linebreak\\fancyhead{ИУ}"
    cleaned_glyph = title_quality.clean_glyph_artifacts(dirty_glyph)
    assert "/guillemot" not in cleaned_glyph and "\\linebreak" not in cleaned_glyph
    assert "«Дискретный анализ»" in cleaned_glyph, cleaned_glyph
    assert title_quality.is_garbage_title("/guillemotleft.cyrДискретный анализ/guillemotright.cyr")

    # CJK / boilerplate защита (id=1186, id=683)
    cjk_100k = ("一二三四五六七八九十" * 5000) + ("Абвгде " * 1000)
    is_junk, reason = title_quality.is_junk_text_content(cjk_100k, filename="dump.txt")
    assert is_junk and reason == "cjk_corrupt_binary", (is_junk, reason)
    assert extractors.validate_extracted_text(cjk_100k, filename="dump.txt")[0] is True

    gitlab_stub = "Add your files\nTo make it easy for you to get started with GitLab, here's a list of recommended next steps."
    assert title_quality.is_junk_text_content(gitlab_stub)[0] is True
    mit_txt = "MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy of this software."
    assert title_quality.is_junk_text_content(mit_txt)[0] is True
    edu_txt = "Лекция 1. Теорема Коши и дифференциальные уравнения.\n" * 20
    assert title_quality.is_junk_text_content(edu_txt) == (False, "")

    # Заглушки в sanitize_vision_summary
    assert public_sanitize.sanitize_vision_summary("Описание изображения (DeepSeek Vision)") is None
    assert public_sanitize.sanitize_vision_summary("titlepage") is None
    assert public_sanitize.sanitize_vision_summary("Add your files") is None

    # Гейты учебной ценности (OWN-06, CAT-004, SCR-004)
    cover_txt = "Московский авиационный институт\nИнститут № 8\nКафедра 806\nВыполнил студент\nПроверил преподаватель\nМосква 2025"
    assert title_quality.is_cover_page_only(cover_txt, page_count=1) is True
    assert title_quality.is_cover_page_only("Схема принципиальная: R1=10 кОм, U=220В", page_count=1) is False

    for j_txt in ("Ведомость группы М8О-211Б", "Список с оценками за экзамен", "Расписание занятий на семестр"):
        assert privacy.is_personal_journal(j_txt) is True, j_txt

    for non_edu in ("пустая страница тетради", "только титульный лист", "ведомость оценок группы", "портрет преподавателя"):
        parsed = vision.parse_vision_json(json.dumps({"title": non_edu, "is_educational": True, "confidence": 0.9}))
        assert parsed.get("is_educational") is False, (non_edu, parsed)

    assert "титульн" in vision.VISION_SYSTEM.lower() and "ведомост" in vision.VISION_SYSTEM.lower()
    assert "титульн" in ugc_audit._AUDIT_SYSTEM.lower()

    from app import worker_helpers

    assert "reports maintenance:" in worker_helpers.LOCKED_QUARANTINE_NOTE_PREFIXES


def main() -> int:
    tests = [
        ("anti_false_redactions_golden_corpus", test_anti_false_redactions_golden_corpus),
        ("pii_leaks_and_secrets_redacted", test_pii_leaks_and_secrets_redacted),
        ("ooxml_svg_and_hybrid_pdf", test_ooxml_svg_and_hybrid_pdf),
        ("censorship_homoglyph_domains_and_ugc_gates", test_censorship_homoglyph_domains_and_ugc_gates),
        ("naming_cjk_and_educational_gates", test_naming_cjk_and_educational_gates),
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(tests) - failed}/{len(tests)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
