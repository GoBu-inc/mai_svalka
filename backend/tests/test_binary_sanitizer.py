"""Тесты необратимой ПДн-редакции бинарников `BinarySanitizer` (W2-02a, без сети и без torch).

Запуск: `docker compose exec -T backend python -m tests.test_binary_sanitizer`
В лёгком CI без PyMuPDF/pytesseract соответствующие проверки аккуратно помечаются `SKIP`.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

from app.services import binary_sanitizer
from app.services.binary_sanitizer import (
    BinarySanitizer,
    generate_webp_previews,
    sanitize_binary,
)
from app.services.privacy import residual_pii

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


def _make_text_pdf() -> bytes:
    fitz = binary_sanitizer._import_pymupdf()
    doc = fitz.open()
    page = doc.new_page()
    font_kwargs = {}
    if Path(_DEJAVU_FONT).is_file():
        font_kwargs = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT}

    lines = [
        "Лабораторная работа №3",
        "Выполнил студент: Смирнов Алексей Петрович",
        "Группа М8О-307Б-22, код М40-108БВ",
        "Телефон: +7 (999) 123-45-67",
        "Email: student.smirnov@gmail.com",
        "Telegram: https://t.me/smirnov_mai",
        "Repo: https://github.com/smirnov99/mai-labs",
        "Закон Ома, метод Гаусса, преобразование Фурье",
        "Проверил: доц. Петров П.П.",
    ]
    y = 72
    for line in lines:
        page.insert_text((50, y), line, fontsize=11, **font_kwargs)
        y += 24

    # Аннотация и встроенный файл
    annot = page.add_text_annot((400, 100), "Секретный комментарий Смирнова М8О-307Б-22")
    annot.set_info(title="Смирнов")
    annot.update()
    doc.embfile_add("secret.txt", b"secret attachment data")

    # Метаданные + XMP
    doc.set_metadata(
        {
            "title": "Отчёт Смирнова М8О-307Б-22",
            "author": "Смирнов Алексей Петрович",
            "creator": "Microsoft Word - Смирнов",
            "producer": "Adobe Acrobat",
            "subject": "Личные данные",
            "keywords": "smirnov, М8О-307Б-22",
        }
    )
    doc.set_xml_metadata(
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        "<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
        "<rdf:Description dc:creator='Smirnov Alexey' xmlns:dc='http://purl.org/dc/elements/1.1/'/>"
        "</rdf:RDF></x:xmpmeta><?xpacket end='w'?>"
    )
    # Имитация JS-действия в каталоге
    catalog = doc.pdf_catalog()
    js_xref = doc.get_new_xref()
    doc.update_object(js_xref, "<< /S /JavaScript /JS (app.alert('hi')) >>")
    doc.xref_set_key(catalog, "OpenAction", f"{js_xref} 0 R")

    data = doc.tobytes(garbage=0, deflate=False)
    doc.close()
    # Инкрементальная вторая ревизия через файл для проверки схлопывания %%EOF -> 1
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(data)
        tmp_pdf = tf.name
    try:
        doc2 = fitz.open(tmp_pdf)
        p2 = doc2.new_page()
        p2.insert_text((50, 72), "Вторая страница: метод Крамера", fontsize=11, **font_kwargs)
        doc2.saveIncr()
        doc2.close()
        return Path(tmp_pdf).read_bytes()
    finally:
        try:
            os.unlink(tmp_pdf)
        except OSError:
            pass


def test_text_pdf_redaction_and_webp_previews() -> None:
    if not _has_fitz():
        print("SKIP test_text_pdf_redaction_and_webp_previews: PyMuPDF недоступен")
        return
    fitz = binary_sanitizer._import_pymupdf()
    raw = _make_text_pdf()
    assert len(re.findall(rb"%%EOF", raw)) >= 2, "фикстура должна содержать >=2 %%EOF"

    res = sanitize_binary(
        raw,
        filename="ЛР3_Смирнов_М8О-307Б-22.pdf",
        title="Лабораторная работа 3 по физике",
        anonymous=True,
        owner_login="smirnov99",
        repo_name="mai-labs",
    )
    assert res.ok is True, f"ожидался ok=True, получено: {res}"
    assert res.status == "clean"
    assert res.clean_bytes is not None
    assert res.redactions_count >= 1
    assert res.pages_count == 2

    clean = res.clean_bytes
    assert len(re.findall(rb"%%EOF", clean)) == 1, "должна остаться ровно 1 ревизия %%EOF"
    assert b"/JavaScript" not in clean and b"/OpenAction" not in clean

    doc = fitz.open(stream=clean, filetype="pdf")
    try:
        meta = doc.metadata or {}
        assert not meta.get("author"), meta
        assert not meta.get("creator"), meta
        assert not meta.get("producer"), meta
        assert not meta.get("keywords"), meta
        assert not doc.get_xml_metadata(), "XMP должен быть пуст"
        assert doc.embfile_count() == 0, "вложения должны быть удалены"
        for page in doc:
            assert not list(page.annots() or []), "аннотации должны быть удалены"
        extracted_fitz = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()

    # Проверка отсутствия ПДн/шифров через fitz
    for forbidden in ("М8О-307Б-22", "М40-108БВ", "123-45-67", "smirnov@gmail", "smirnov_mai", "smirnov99"):
        assert forbidden not in extracted_fitz, f"утечка {forbidden!r} в fitz-тексте: {extracted_fitz!r}"
    assert not residual_pii(extracted_fitz), residual_pii(extracted_fitz)

    # Сохранение учёных и преподавателя
    for expected in ("Ома", "Гаусса", "Фурье", "Петров"):
        assert expected in extracted_fitz, f"потерян термин/преподаватель {expected!r}: {extracted_fitz!r}"

    # Пост-проверка CLI pdftotext (если установлен)
    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(clean)
            tmp_path = tf.name
        try:
            proc = subprocess.run(
                [pdftotext_bin, "-enc", "UTF-8", "-nopgbrk", tmp_path, "-"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
                check=True,
            )
            pt_text = proc.stdout.decode("utf-8", errors="ignore")
            for forbidden in ("М8О-307Б-22", "М40-108БВ", "123-45-67", "smirnov@gmail", "smirnov_mai"):
                assert forbidden not in pt_text, f"утечка {forbidden!r} в pdftotext: {pt_text!r}"
            assert "Петров" in pt_text and "Фурье" in pt_text, pt_text
        finally:
            os.unlink(tmp_path)

    # WebP-превью поверх очищенных байтов
    previews = generate_webp_previews(clean, "pdf", max_pages=3)
    assert len(previews) == 2
    for wb in previews:
        assert wb[:4] == b"RIFF" and wb[8:12] == b"WEBP"
        with Image.open(io.BytesIO(wb)) as pimg:
            assert pimg.format == "WEBP"
            assert pimg.width <= 1200


def _make_pii_image_bytes(fmt: str = "JPEG") -> bytes:
    img = Image.new("RGB", (1100, 420), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = (
        ImageFont.truetype(_DEJAVU_FONT, 30)
        if Path(_DEJAVU_FONT).is_file()
        else ImageFont.load_default()
    )
    draw.text((40, 60), "Закон Ома и метод Гаусса", fill=(0, 0, 0), font=font)
    draw.text((40, 140), "Email: leak.user@gmail.com", fill=(0, 0, 0), font=font)
    draw.text((40, 220), "Phone: +7 999 123 45 67", fill=(0, 0, 0), font=font)
    draw.text((40, 300), "https://t.me/secret_user", fill=(0, 0, 0), font=font)

    exif = img.getexif()
    exif[271] = "TestCameraMake"  # Make
    exif[272] = "TestCameraModel"  # Model
    exif[315] = "Ivanov Ivan"  # Artist

    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    elif fmt == "WEBP":
        img.save(buf, format="WEBP", quality=92, exif=exif.tobytes())
    else:
        from PIL import PngImagePlugin

        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "Ivanov Ivan")
        img.save(buf, format="PNG", pnginfo=info)
    return buf.getvalue()


def test_images_and_scan_pdf_redaction() -> None:
    if not _has_tesseract():
        print("SKIP test_images_and_scan_pdf_redaction: tesseract недоступен")
        return
    pytesseract = binary_sanitizer._import_pytesseract()

    for fmt, ext in (("JPEG", "jpg"), ("PNG", "png"), ("WEBP", "webp")):
        raw = _make_pii_image_bytes(fmt)
        res = sanitize_binary(raw, filename=f"scan.{ext}", anonymous=True)
        assert res.ok is True, f"{fmt}: {res}"
        assert res.status == "clean"
        assert res.clean_bytes is not None
        assert b"Exif\x00\x00" not in res.clean_bytes
        assert b"<x:xmpmeta" not in res.clean_bytes
        assert b"Ivanov Ivan" not in res.clean_bytes

        with Image.open(io.BytesIO(res.clean_bytes)) as cimg:
            assert len(cimg.getexif()) == 0, f"{fmt}: EXIF не очищен"
            check_text = pytesseract.image_to_string(cimg.convert("L"), lang="rus+eng", timeout=30)
            assert not binary_sanitizer._detect_residual_pii(check_text, check_ocr_fuzzy=True), (
                f"{fmt}: остаточные ПДн: {check_text!r}"
            )

    if _has_fitz():
        fitz = binary_sanitizer._import_pymupdf()
        img_bytes = _make_pii_image_bytes("PNG")
        scan_doc = fitz.open()
        p = scan_doc.new_page(width=595, height=300)
        p.insert_image(p.rect, stream=img_bytes)
        scan_doc.set_metadata({"author": "Secret Scanner"})
        scan_raw = scan_doc.tobytes()
        scan_doc.close()

        scan_res = sanitize_binary(scan_raw, filename="scan.pdf", anonymous=True)
        assert scan_res.ok is True, scan_res
        assert scan_res.status == "clean"
        assert scan_res.clean_bytes is not None
        assert len(re.findall(rb"%%EOF", scan_res.clean_bytes)) == 1
        assert b"Secret Scanner" not in scan_res.clean_bytes


def _make_docx_fixture() -> bytes:
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    m_ns = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{w_ns}" xmlns:m="{m_ns}" xmlns:r="{r_ns}">
  <w:body>
    <w:p>
      <w:r><w:t xml:space="preserve">Студент Смир</w:t></w:r>
      <w:r><w:t xml:space="preserve">нов Иван </w:t></w:r>
      <w:r><w:t xml:space="preserve">Иванович М8О-307Б-22</w:t></w:r>
    </w:p>
    <w:p>
      <w:ins w:id="1" w:author="Смирнов Иван" w:date="2026-01-01T00:00:00Z">
        <w:r><w:t>Метод Гаусса и закон Ома</w:t></w:r>
      </w:ins>
      <w:del w:id="2" w:author="Смирнов Иван" w:date="2026-01-01T00:00:00Z">
        <w:r><w:delText>Удалённый телефон +7 999 111 22 33</w:delText></w:r>
      </w:del>
    </w:p>
    <w:p>
      <m:oMath><m:r><m:t>E=mc^2</m:t></m:r></m:oMath>
    </w:p>
  </w:body>
</w:document>"""
    header_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:hdr xmlns:w="{w_ns}"><w:p><w:r><w:t>гр. М40-108БВ</w:t></w:r></w:p></w:hdr>"""
    core_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
  xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:title>Report</dc:title><dc:creator>Смирнов Иван</dc:creator>
  <cp:lastModifiedBy>Петр Сидоров</cp:lastModifiedBy>
</cp:coreProperties>"""
    app_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">
  <Company>Личный ПК Смирнова</Company><Manager>Смирнов</Manager>
</Properties>"""
    rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties" Target="docProps/custom.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="file:///C:/Users/ivanov/Desktop/lab.docx" TargetMode="External"/>
</Relationships>"""
    ct_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Override PartName="/docProps/custom.xml" ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml"/>
  <Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>
</Types>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/header1.xml", header_xml)
        zf.writestr("word/comments.xml", "<w:comments xmlns:w='" + w_ns + "'><w:comment w:author='Ivanov'/></w:comments>")
        zf.writestr("word/people.xml", "<w15:people xmlns:w15='urn:x'/>")
        zf.writestr("word/settings.xml", f"<w:settings xmlns:w='{w_ns}'><w:trackRevisions/></w:settings>")
        zf.writestr("customXml/item1.xml", "<data>Ivanov</data>")
        zf.writestr("docProps/core.xml", core_xml)
        zf.writestr("docProps/app.xml", app_xml)
        zf.writestr("docProps/custom.xml", "<Properties><property name='author'>Ivanov</property></Properties>")
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("[Content_Types].xml", ct_xml)
    return buf.getvalue()


def _make_xlsx_fixture() -> bytes:
    x_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{x_ns}"><sheets><sheet name="Расчёт" sheetId="1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            f'<sst xmlns="{x_ns}"><si><t>Метод Гаусса</t></si>'
            f'<si><t>student@gmail.com +7 999 123 45 67</t></si></sst>',
        )
        zf.writestr("xl/comments1.xml", f'<comments xmlns="{x_ns}"/>')
        zf.writestr("docProps/core.xml", "<cp:coreProperties xmlns:cp='http://schemas.openxmlformats.org/package/2006/metadata/core-properties' xmlns:dc='http://purl.org/dc/elements/1.1/'><dc:creator>Ivanov</dc:creator></cp:coreProperties>")
    return buf.getvalue()


def _make_pptx_fixture() -> bytes:
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ppt/presentation.xml", f'<p:presentation xmlns:p="{p_ns}"/>')
        zf.writestr(
            "ppt/slides/slide1.xml",
            f'<p:sld xmlns:p="{p_ns}" xmlns:a="{a_ns}"><p:cSld><p:spTree>'
            '<p:sp><p:txBody><a:p><a:r><a:t>Преобразование Фурье</a:t></a:r></a:p>'
            '<a:p><a:r><a:t>Контакты: </a:t></a:r><a:r><a:t>https://t.me/my_tg</a:t></a:r></a:p>'
            '</p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
        )
        zf.writestr("ppt/notesSlides/notesSlide1.xml", f'<p:notes xmlns:p="{p_ns}"/>')
        zf.writestr("ppt/comments/comment1.xml", f'<p:cmLst xmlns:p="{p_ns}"/>')
        zf.writestr("docProps/core.xml", "<cp:coreProperties xmlns:cp='http://schemas.openxmlformats.org/package/2006/metadata/core-properties' xmlns:dc='http://purl.org/dc/elements/1.1/'><dc:creator>Ivanov</dc:creator></cp:coreProperties>")
    return buf.getvalue()


def test_ooxml_docx_xlsx_pptx_and_attacks() -> None:
    # DOCX
    docx_res = sanitize_binary(_make_docx_fixture(), filename="lab.docx", title="Лабораторная работа", anonymous=True)
    assert docx_res.ok is True and docx_res.status == "clean", docx_res
    assert docx_res.clean_bytes is not None
    with zipfile.ZipFile(io.BytesIO(docx_res.clean_bytes)) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        for gone in ("docProps/custom.xml", "word/comments.xml", "word/people.xml", "customXml/item1.xml"):
            assert gone not in names, f"{gone} не удалён"
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "<m:oMath>" in doc_xml and "E=mc^2" in doc_xml, "формула OMML повреждена"
        assert "w:author" not in doc_xml and "w:delText" not in doc_xml
        assert "111 22 33" not in doc_xml and "М8О-307Б-22" not in doc_xml
        assert "Метод Гаусса" in doc_xml
        hdr_xml = zf.read("word/header1.xml").decode("utf-8")
        assert "М40-108БВ" not in hdr_xml
        core_xml = zf.read("docProps/core.xml").decode("utf-8")
        assert "Смирнов" not in core_xml and "Сидоров" not in core_xml
        app_xml = zf.read("docProps/app.xml").decode("utf-8")
        assert "Смирнов" not in app_xml
        rels_xml = zf.read("_rels/.rels").decode("utf-8")
        assert "file:///C:/Users/ivanov" not in rels_xml
        settings_xml = zf.read("word/settings.xml").decode("utf-8")
        assert "trackRevisions" not in settings_xml

    # XLSX
    xlsx_res = sanitize_binary(_make_xlsx_fixture(), filename="calc.xlsx", anonymous=True)
    assert xlsx_res.ok is True and xlsx_res.status == "clean", xlsx_res
    with zipfile.ZipFile(io.BytesIO(xlsx_res.clean_bytes or b"")) as zf:
        assert zf.testzip() is None
        assert "xl/comments1.xml" not in zf.namelist()
        ss = zf.read("xl/sharedStrings.xml").decode("utf-8")
        assert "student@gmail.com" not in ss and "Метод Гаусса" in ss

    # PPTX
    pptx_res = sanitize_binary(_make_pptx_fixture(), filename="slides.pptx", anonymous=True)
    assert pptx_res.ok is True and pptx_res.status == "clean", pptx_res
    with zipfile.ZipFile(io.BytesIO(pptx_res.clean_bytes or b"")) as zf:
        assert zf.testzip() is None
        assert "ppt/notesSlides/notesSlide1.xml" not in zf.namelist()
        assert "ppt/comments/comment1.xml" not in zf.namelist()
        sl = zf.read("ppt/slides/slide1.xml").decode("utf-8")
        assert "t.me/my_tg" not in sl and "Преобразование Фурье" in sl

    # XXE
    xxe_buf = io.BytesIO()
    with zipfile.ZipFile(xxe_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>',
        )
    xxe_res = sanitize_binary(xxe_buf.getvalue(), filename="evil.docx", anonymous=True)
    assert xxe_res.ok is False and xxe_res.status == "failed" and xxe_res.note == "xxe_blocked", xxe_res

    # Zip Bomb (ratio > 100)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"A" * (512 * 1024))
    bomb_res = sanitize_binary(bomb_buf.getvalue(), filename="bomb.docx", anonymous=True)
    assert bomb_res.ok is False and bomb_res.status == "failed" and "zip_bomb" in bomb_res.note, bomb_res


def test_ipynb_code_and_tex() -> None:
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "authors": [{"name": "Иванов Иван"}],
            "colab": {"name": "secret"},
            "widgets": {"a": 1},
            "kernelspec": {"name": "py3", "argv": ["C:\\Users\\ivanov\\py.exe"]},
        },
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": ["# Метод Гаусса\n", "Формула: $E=mc^2$\n", "Email: test@gmail.com\n"],
            },
            {
                "cell_type": "code",
                "execution_count": 7,
                "metadata": {},
                "source": [
                    "# @param x: input\n",
                    "# Выполнил студент: Иванов И.И. гр. М8О-307Б-22\n",
                    "p = r'C:\\Users\\ivanov\\data.csv'\n",
                ],
                "outputs": [
                    {"output_type": "stream", "name": "stdout", "text": ["C:\\Users\\ivanov\\out.txt\n"]},
                    {"output_type": "error", "ename": "ValueError", "evalue": "boom", "traceback": ["/home/ivanov/x.py"]},
                ],
            },
        ],
    }
    nb_res = sanitize_binary(json.dumps(nb).encode("utf-8"), filename="lab.ipynb", anonymous=True)
    assert nb_res.ok is True and nb_res.status == "clean", nb_res
    parsed = json.loads((nb_res.clean_bytes or b"").decode("utf-8"))
    assert "authors" not in parsed["metadata"]
    assert "colab" not in parsed["metadata"]
    assert "widgets" not in parsed["metadata"]
    assert parsed["cells"][1]["execution_count"] is None
    assert parsed["cells"][1]["outputs"] == []
    code_src = "".join(parsed["cells"][1]["source"])
    assert "@param" in code_src
    assert "ivanov" not in code_src.lower()
    assert "М8О-307Б-22" not in code_src
    md_src = "".join(parsed["cells"][0]["source"])
    assert "$E=mc^2$" in md_src and "Метод Гаусса" in md_src and "test@gmail.com" not in md_src

    tex_src = (
        "\\documentclass{article}\n"
        "\\author{Иванов Иван Иванович}\n"
        "\\begin{document}\n"
        "\\begin{equation} \\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2} \\end{equation}\n"
        "% путь C:\\Users\\ivanov\\doc.tex\n"
        "\\end{document}\n"
    ).encode("utf-8")
    tex_res = sanitize_binary(tex_src, filename="paper.tex", anonymous=True)
    assert tex_res.ok is True and tex_res.status == "clean", tex_res
    tex_out = (tex_res.clean_bytes or b"").decode("utf-8")
    assert "Иванов" not in tex_out and "ivanov" not in tex_out.lower()
    assert "\\begin{equation}" in tex_out and "\\frac{\\sqrt{\\pi}}{2}" in tex_out

    py_src = (
        "# Выполнил: студент гр. М3О-111Б\n"
        "# @param n размер матрицы\n"
        "def solve(n):\n"
        "    return n * 2\n"
    ).encode("utf-8")
    py_res = sanitize_binary(py_src, filename="lab.py", anonymous=True)
    assert py_res.ok is True and py_res.status == "clean", py_res
    py_out = (py_res.clean_bytes or b"").decode("utf-8")
    assert "@param" in py_out and "def solve(n):" in py_out and "М3О-111Б" not in py_out


def test_fail_closed_cases() -> None:
    # 1. Зашифрованный PDF
    if _has_fitz():
        fitz = binary_sanitizer._import_pymupdf()
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Encrypted secret")
        enc_bytes = doc.tobytes(
            encryption=fitz.PDF_ENCRYPT_AES_256,
            owner_pw="owner123",
            user_pw="user123",
        )
        doc.close()
        enc_res = sanitize_binary(enc_bytes, filename="enc.pdf", anonymous=True)
        assert enc_res.ok is False and enc_res.status == "failed" and enc_res.note == "encrypted", enc_res

    # 2. Legacy OLE2 (.xls -> legacy_ole2; ошибка конвертации .doc -> doc_legacy)
    xls_res = sanitize_binary(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 128, filename="old.xls")
    assert xls_res.ok is False and xls_res.status == "manual_review" and xls_res.note == "legacy_ole2"
    orig_doc_conv = getattr(binary_sanitizer, "convert_legacy_doc_to_pdf", None)
    try:
        from app.services.worker_doc_convert import DocConversionError

        def _fail_doc(*_a, **_k):
            raise DocConversionError("simulated corrupt doc")

        binary_sanitizer.convert_legacy_doc_to_pdf = _fail_doc  # type: ignore[attr-defined]
        doc_res = sanitize_binary(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 128, filename="old.doc")
        assert doc_res.ok is False and doc_res.status == "manual_review" and doc_res.note == "doc_legacy"
    finally:
        if orig_doc_conv is not None:
            binary_sanitizer.convert_legacy_doc_to_pdf = orig_doc_conv  # type: ignore[attr-defined]

    # 3. Макрос .docm
    macro_res = sanitize_binary(b"PK\x03\x04fake", filename="macro.docm")
    assert macro_res.ok is False and macro_res.status == "manual_review" and macro_res.note == "macro_or_embedded"

    # 4. .rar
    rar_res = sanitize_binary(b"Rar!\x1a\x07\x00" + b"\x00" * 32, filename="arch.rar")
    assert rar_res.ok is False and rar_res.status == "manual_review" and rar_res.note == "unsupported_binary"

    # 5. .zip (нераспакованный)
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("notes.txt", "hello")
    zip_res = sanitize_binary(zbuf.getvalue(), filename="bundle.zip", anonymous=True)
    assert zip_res.ok is False and zip_res.status == "manual_review" and zip_res.note == "archive_requires_unpack"

    # 6. Официальный материал (сохраняет автора, но блокирует шифрование)
    off_res = BinarySanitizer.sanitize(
        "Пособие доц. Петров П.П., contact@mai.ru".encode("utf-8"),
        filename="manual.txt",
        anonymous=False,
        official_source=True,
    )
    assert off_res.ok is True and off_res.status == "skipped_official"

    # 7. Искусственный остаточный residual_pii -> fail-closed
    orig_det = binary_sanitizer._detect_residual_pii
    try:
        binary_sanitizer._detect_residual_pii = lambda *a, **k: ["phone"]  # type: ignore[assignment]
        res_pii = sanitize_binary("Обычный учебный текст".encode("utf-8"), filename="a.txt", anonymous=True)
        assert res_pii.ok is False and res_pii.status == "failed" and res_pii.note == "residual_pii"
    finally:
        binary_sanitizer._detect_residual_pii = orig_det


def main() -> int:
    tests = [
        ("text_pdf_redaction_and_webp_previews", test_text_pdf_redaction_and_webp_previews),
        ("images_and_scan_pdf_redaction", test_images_and_scan_pdf_redaction),
        ("ooxml_docx_xlsx_pptx_and_attacks", test_ooxml_docx_xlsx_pptx_and_attacks),
        ("ipynb_code_and_tex", test_ipynb_code_and_tex),
        ("fail_closed_cases", test_fail_closed_cases),
    ]
    ok = True
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            ok = False
    if "torch" in sys.modules:
        print("FAIL no_torch: torch попал в sys.modules")
        ok = False
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(tests)} групп)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
