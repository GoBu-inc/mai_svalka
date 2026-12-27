"""Обезличивание PDF: векторная редакция, гибридные растры (PII-008) и OCR fallback (Фаза F.2)."""
from __future__ import annotations

import gc
import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any

from PIL import Image

from .image_redactor import _redact_pil_image
from .models import (
    MAX_OCR_REDACT_PAGES,
    MAX_REDACT_PDF_PAGES,
    OCR_DPI,
    OCR_MAX_SIDE,
    SUBPROCESS_TIMEOUT,
    TEMPFILE_THRESHOLD_BYTES,
    SanitizeResult,
    _import_pymupdf,
    pkg_attr,
)
from .text_shield import (
    SanitizeContext,
    _core_sanitize_title,
    _detect_residual_pii,
    _find_changed_token_indices,
    _sanitize_text_strict,
)

logger = logging.getLogger(__name__)


def _pdf_fail(
    note: str,
    *,
    status: str = "failed",
    residual: list[str] | None = None,
    redactions: int = 0,
    pages: int | None = None,
) -> SanitizeResult:
    return SanitizeResult(
        ok=False, status=status, clean_bytes=None, ext="pdf", mime_type="application/pdf",
        note=note, residual_pii=residual or [], redactions_count=redactions, pages_count=pages,
    )


def _remove_dict_keys(doc: Any, xref: int, keys: tuple[str, ...]) -> None:
    """Физически удаляет ключи из PDF-словаря `xref` (без следов `/Key null`)."""
    try:
        obj = str(doc.xref_object(xref, compressed=False) or "")
    except Exception:  # noqa: BLE001
        return
    if not obj.strip().startswith("<<"):
        return
    updated = obj
    for key in keys:
        updated = re.sub(
            rf"/{re.escape(key)}\s+(?:\d+\s+\d+\s+R|null|/[A-Za-z0-9._+\-]+|\[[^\]]*\]|\((?:\\.|[^\\)])*\)|<<[^>]*>>)",
            "",
            updated,
        )
    if updated != obj:
        try:
            doc.update_object(xref, updated)
        except Exception:  # noqa: BLE001
            pass


def _strip_pdf_scripts_and_actions(doc: Any, fitz: Any) -> None:
    """Физически удаляет `/JS`, `/JavaScript`, `/AA`, `/OpenAction` и встроенные файлы."""
    try:
        for name in list(doc.embfile_names()):
            doc.embfile_del(name)
    except Exception:  # noqa: BLE001
        pass
    catalog_xref = doc.pdf_catalog()
    try:
        names_kind, names_val = doc.xref_get_key(catalog_xref, "Names")
        if names_kind == "xref":
            _remove_dict_keys(doc, int(names_val.split()[0]), ("EmbeddedFiles", "JavaScript"))
        elif names_kind == "dict":
            _remove_dict_keys(doc, catalog_xref, ("Names",))
    except Exception:  # noqa: BLE001
        pass
    _remove_dict_keys(doc, catalog_xref, ("OpenAction", "AA", "JS", "JavaScript"))
    try:
        pm_kind, pm_val = doc.xref_get_key(catalog_xref, "PageMode")
        if pm_kind == "name" and "Attach" in str(pm_val):
            _remove_dict_keys(doc, catalog_xref, ("PageMode",))
    except Exception:  # noqa: BLE001
        pass
    for page in doc:
        for getter, deleter in ((page.annots, page.delete_annot), (page.widgets, page.delete_widget)):
            try:
                for item in list(getter() or []):
                    deleter(item)
            except Exception:  # noqa: BLE001
                pass
        _remove_dict_keys(doc, page.xref, ("AA",))


def _strip_pdf_metadata(doc: Any, *, title: str = "") -> None:
    try:
        doc.set_metadata({
            "title": (_core_sanitize_title(title) if title else ""),
            "author": "", "subject": "", "keywords": "",
            "creator": "", "producer": "", "creationDate": "", "modDate": "",
        })
    except Exception:  # noqa: BLE001
        pass
    try:
        doc.del_xml_metadata()
    except Exception:  # noqa: BLE001
        pass


def _pdf_text_via_pdftotext(pdf_path: str) -> str | None:
    bin_path = shutil.which("pdftotext")
    if not bin_path:
        return None
    try:
        proc = subprocess.run(
            [bin_path, "-enc", "UTF-8", "-nopgbrk", pdf_path, "-"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=SUBPROCESS_TIMEOUT, check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", errors="ignore")
    except Exception as exc:  # noqa: BLE001
        logger.debug("binary_sanitizer: pdftotext недоступен/упал: %s", exc)
    return None


def _unlink_silent(*paths: str | None) -> None:
    for p in paths:
        if p:
            try:
                os.unlink(p)
            except OSError:
                pass


def _pdf_verify_text(
    clean_bytes: bytes, *, fitz: Any, owner_login: str = "", repo_name: str = "",
) -> tuple[list[str], list[int]]:
    """Пост-верификация PDF через `fitz` и `pdftotext`. Возвращает `(issues, bad_pages)`."""
    residual_fn = pkg_attr("_detect_residual_pii", _detect_residual_pii)
    issues: list[str] = []
    bad_pages: list[int] = []
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(clean_bytes)
        tmp_path = tmp.name
    try:
        doc = fitz.open(tmp_path)
        try:
            for idx, page in enumerate(doc):
                p_issues = residual_fn(page.get_text("text") or "", owner_login=owner_login, repo_name=repo_name, body_mode=True)
                if p_issues:
                    bad_pages.append(idx)
                    for item in p_issues:
                        if item not in issues:
                            issues.append(item)
        finally:
            doc.close()
        if (pt_text := _pdf_text_via_pdftotext(tmp_path)):
            for item in residual_fn(pt_text, owner_login=owner_login, repo_name=repo_name, body_mode=True):
                if item not in issues:
                    issues.append(item)
    finally:
        _unlink_silent(tmp_path)
    return issues, bad_pages


def _detect_hybrid_image_pages(doc: Any) -> set[int]:
    """Определяет страницы гибридных PDF с существенными встроенными растрами (`PII-008`)."""
    hybrid_pages: set[int] = set()
    for pno, page in enumerate(doc):
        page_rect = getattr(page, "rect", None)
        page_area = max(1.0, float(page_rect.width * page_rect.height)) if page_rect else 1.0
        has_large_raster = False
        total_bbox_area = 0.0
        try:
            img_infos = list(page.get_image_info(xrefs=True) or [])
        except Exception:  # noqa: BLE001
            img_infos = []

        if img_infos:
            for info in img_infos:
                iw, ih = int(info.get("width") or 0), int(info.get("height") or 0)
                if iw <= 8 and ih <= 8:
                    continue
                if iw >= 150 and ih >= 150:
                    has_large_raster = True
                    break
                bbox = info.get("bbox")
                if bbox and len(bbox) == 4:
                    total_bbox_area += max(0.0, (float(bbox[2]) - float(bbox[0])) * (float(bbox[3]) - float(bbox[1])))
            if has_large_raster or (total_bbox_area / page_area) >= 0.05:
                hybrid_pages.add(pno)
                continue

        try:
            raw_imgs = list(page.get_images(full=True) or [])
        except Exception:  # noqa: BLE001
            raw_imgs = []
        for item in raw_imgs:
            if len(item) >= 4 and int(item[2] or 0) >= 150 and int(item[3] or 0) >= 150:
                hybrid_pages.add(pno)
                break
    return hybrid_pages


def _rasterize_and_ocr_pdf_pages(
    src_path: str, *, fitz: Any, page_indices: set[int] | None, anonymous: bool,
    official_source: bool, title: str = "", owner_login: str = "", repo_name: str = "",
) -> tuple[bytes | None, int, list[str], int]:
    """Рендерит указанные (или все) страницы PDF в 200 DPI grayscale, делает OCR-redaction."""
    redact_fn = pkg_attr("_redact_pil_image", _redact_pil_image)
    doc, out_doc = fitz.open(src_path), fitz.open()
    redactions, residual = 0, []
    total_pages = int(doc.page_count)
    try:
        if page_indices is None and total_pages > MAX_OCR_REDACT_PAGES and anonymous and not official_source:
            return None, total_pages, ["scan_too_many_pages"], 0
        mat = fitz.Matrix(OCR_DPI / 72.0, OCR_DPI / 72.0)
        for pno in range(total_pages):
            page = doc[pno]
            if page_indices is not None and pno not in page_indices:
                out_doc.insert_pdf(doc, from_page=pno, to_page=pno)
                continue
            pix = page.get_pixmap(matrix=mat, colorspace=fitz.csGRAY, alpha=False)
            try:
                pil_img = Image.frombytes("L", [pix.width, pix.height], pix.samples)
                if max(pil_img.size) > OCR_MAX_SIDE:
                    s = OCR_MAX_SIDE / float(max(pil_img.size))
                    pil_img = pil_img.resize((max(1, int(pil_img.size[0] * s)), max(1, int(pil_img.size[1] * s))), Image.LANCZOS)
                clean_img, page_red, page_res = redact_fn(
                    pil_img, anonymous=anonymous and not official_source,
                    owner_login=owner_login, repo_name=repo_name,
                    context=SanitizeContext(body_mode=True, page_index=pno),
                )
                redactions += page_red
                for item in page_res:
                    if item not in residual:
                        residual.append(item)
                img_buf = io.BytesIO()
                clean_img.save(img_buf, format="JPEG", quality=85, optimize=True)
                rect = page.rect
                out_doc.new_page(width=rect.width, height=rect.height).insert_image(rect, stream=img_buf.getvalue())
            finally:
                del pix
            if (pno + 1) % 5 == 0:
                fitz.TOOLS.store_shrink(100)
                gc.collect()
        _strip_pdf_metadata(out_doc, title=title)
        return out_doc.tobytes(garbage=4, deflate=True, clean=True), total_pages, residual, redactions
    finally:
        out_doc.close()
        doc.close()


def _redact_vector_pdf_pages(doc: Any, fitz: Any, *, owner_login: str, repo_name: str) -> int:
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    changed_fn = pkg_attr("_find_changed_token_indices", _find_changed_token_indices)
    redactions, ctx = 0, SanitizeContext(body_mode=True, page_index=0)
    for pno, page in enumerate(doc):
        ctx.page_index, ctx.teacher_budget, ctx.student_budget = pno, 0, 0
        grouped: dict[tuple[int, int], list[tuple]] = {}
        for w in page.get_text("words") or []:
            grouped.setdefault((int(w[5]), int(w[6])), []).append(w)
        sorted_lines = sorted(grouped.values(), key=lambda lw: (min(float(w[1]) for w in lw), min(float(w[0]) for w in lw)))
        page_had_redact = False
        for line_words in sorted_lines:
            line_words.sort(key=lambda item: (int(item[7]), float(item[0])))
            orig_tokens = [str(w[4]) for w in line_words]
            sanitized_line = sanitize_fn(" ".join(orig_tokens), owner_login=owner_login, repo_name=repo_name, body_mode=True, context=ctx)
            bad_indices = changed_fn(orig_tokens, sanitized_line, ocr_fuzzy=False)
            if not bad_indices:
                continue
            runs: list[list[int]] = []
            for idx in bad_indices:
                if runs and idx == runs[-1][-1] + 1:
                    runs[-1].append(idx)
                else:
                    runs.append([idx])
            for run in runs:
                rect = fitz.Rect(
                    min(float(line_words[i][0]) for i in run) - 1.0, min(float(line_words[i][1]) for i in run) - 0.5,
                    max(float(line_words[i][2]) for i in run) + 1.0, max(float(line_words[i][3]) for i in run) + 0.5,
                )
                page.add_redact_annot(rect, text="", fill=(0.08, 0.08, 0.08))
                redactions, page_had_redact = redactions + 1, True
        if page_had_redact:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
        if (pno + 1) % 5 == 0:
            fitz.TOOLS.store_shrink(100)
            gc.collect()
    return redactions


def _sanitize_pdf_bytes(
    data: bytes, *, title: str = "", anonymous: bool = True,
    official_source: bool = False, owner_login: str = "", repo_name: str = "",
) -> SanitizeResult:
    fitz = pkg_attr("_import_pymupdf", _import_pymupdf)()
    ocr_pages_fn = pkg_attr("_rasterize_and_ocr_pdf_pages", _rasterize_and_ocr_pdf_pages)
    use_tmp = len(data) > TEMPFILE_THRESHOLD_BYTES
    src_tmp_path: str | None = None
    out_tmp_path: str | None = None
    try:
        if use_tmp:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tf.write(data)
                src_tmp_path = tf.name
            doc = fitz.open(src_tmp_path)
        else:
            doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        _unlink_silent(src_tmp_path)
        return _pdf_fail(f"pdf_open_error:{type(exc).__name__}")

    redactions, pages_count = 0, 0
    hybrid_ocr_pages: set[int] = set()
    hybrid_failed_res: list[str] = []
    clean_bytes: bytes = b""
    try:
        if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
            return _pdf_fail("encrypted")
        pages_count = int(doc.page_count)
        if pages_count > MAX_REDACT_PDF_PAGES and anonymous and not official_source:
            return _pdf_fail("too_many_pages", status="manual_review", pages=pages_count)

        all_text_len = 0
        for pno, page in enumerate(doc):
            all_text_len += len(re.findall(r"[0-9A-Za-zА-Яа-яЁё]", page.get_text("text") or ""))
            if all_text_len >= 50:
                break
            if (pno + 1) % 10 == 0:
                fitz.TOOLS.store_shrink(100)

        if all_text_len < 50 and anonymous and not official_source:
            doc.close()
            if src_tmp_path is None:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(data)
                    src_tmp_path = tf.name
            scan_bytes, total_pages, residual, scan_red = ocr_pages_fn(
                src_tmp_path, fitz=fitz, page_indices=None, anonymous=True,
                official_source=False, title=title, owner_login=owner_login, repo_name=repo_name,
            )
            if residual == ["scan_too_many_pages"]:
                return _pdf_fail("scan_too_many_pages", status="manual_review", pages=total_pages)
            if residual or scan_bytes is None:
                return _pdf_fail("residual_pii", residual=residual, redactions=scan_red, pages=total_pages)
            return SanitizeResult(
                ok=True, status="clean", clean_bytes=scan_bytes, ext="pdf", mime_type="application/pdf",
                note="scan_ocr_redacted", redactions_count=scan_red, pages_count=total_pages,
            )

        if anonymous and not official_source:
            redactions += _redact_vector_pdf_pages(doc, fitz, owner_login=owner_login, repo_name=repo_name)
            hybrid_ocr_pages = _detect_hybrid_image_pages(doc)
            if len(hybrid_ocr_pages) > MAX_OCR_REDACT_PAGES:
                return _pdf_fail("hybrid_too_many_pages", status="manual_review", pages=pages_count)

        _strip_pdf_scripts_and_actions(doc, fitz)
        _strip_pdf_metadata(doc, title=title)
        if use_tmp or hybrid_ocr_pages:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf_out:
                out_tmp_path = tf_out.name
            doc.save(out_tmp_path, garbage=4, deflate=True, clean=True, incremental=False)
            with open(out_tmp_path, "rb") as fh:
                clean_bytes = fh.read()
        else:
            clean_bytes = doc.tobytes(garbage=4, deflate=True, clean=True)
    except Exception as exc:  # noqa: BLE001
        return _pdf_fail(f"redact_error:{type(exc).__name__}", pages=pages_count or None)
    finally:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass
        if hybrid_ocr_pages and out_tmp_path:
            try:
                ocr_bytes, _tp, ocr_res, ocr_red = ocr_pages_fn(
                    out_tmp_path, fitz=fitz, page_indices=hybrid_ocr_pages, anonymous=True,
                    official_source=False, title=title, owner_login=owner_login, repo_name=repo_name,
                )
            except Exception as exc:  # noqa: BLE001
                ocr_bytes, ocr_res, ocr_red = None, [f"hybrid_ocr_error:{type(exc).__name__}"], 0
            redactions += ocr_red
            if ocr_res or ocr_bytes is None:
                hybrid_failed_res = ocr_res or ["residual_pii"]
            else:
                clean_bytes = ocr_bytes
        _unlink_silent(src_tmp_path, out_tmp_path)

    if hybrid_failed_res:
        return _pdf_fail("residual_pii", residual=hybrid_failed_res, redactions=redactions, pages=pages_count)
    if official_source and not anonymous:
        return SanitizeResult(
            ok=True, status="skipped_official", clean_bytes=clean_bytes, ext="pdf",
            mime_type="application/pdf", redactions_count=0, pages_count=pages_count,
        )

    residual, bad_pages = _pdf_verify_text(clean_bytes, fitz=fitz, owner_login=owner_login, repo_name=repo_name)
    if residual:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf_retry:
            tf_retry.write(clean_bytes)
            retry_path = tf_retry.name
        try:
            ocr_bytes, _tp, ocr_res, ocr_red = ocr_pages_fn(
                retry_path, fitz=fitz, page_indices=(set(bad_pages) if bad_pages else None),
                anonymous=True, official_source=False, title=title, owner_login=owner_login, repo_name=repo_name,
            )
            redactions += ocr_red
            if ocr_bytes is not None and not ocr_res:
                final_res, _ = _pdf_verify_text(ocr_bytes, fitz=fitz, owner_login=owner_login, repo_name=repo_name)
                if not final_res:
                    return SanitizeResult(
                        ok=True, status="clean", clean_bytes=ocr_bytes, ext="pdf", mime_type="application/pdf",
                        note="ocr_fallback_clean", redactions_count=redactions, pages_count=pages_count,
                    )
                residual = final_res
            else:
                residual = ocr_res or residual
        finally:
            _unlink_silent(retry_path)
        return _pdf_fail("residual_pii", residual=residual, redactions=redactions, pages=pages_count)

    return SanitizeResult(
        ok=True, status="clean", clean_bytes=clean_bytes, ext="pdf", mime_type="application/pdf",
        redactions_count=redactions, pages_count=pages_count,
    )
