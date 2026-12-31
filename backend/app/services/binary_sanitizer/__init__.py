"""Необратимое обезличивание бинарников и генерация WebP-превью (W2-02a, Фаза F.2)."""
from __future__ import annotations

from .code_notebook_sanitizer import (
    _sanitize_code_text,
    _sanitize_ipynb_bytes,
    _sanitize_markdown_with_fences,
    _sanitize_plain_or_code,
)
from .drawing_stamp import (
    DrawingClassification,
    WordBox,
    classify_drawing_page,
    classify_raster_drawing_page,
    classify_vector_drawing_page,
    compute_edge_density,
    plan_drawing_redactions,
    verify_drawing_explicit_contacts,
    verify_drawing_words,
)
from .image_redactor import (
    _clean_image_pixels,
    _ocr_group_lines,
    _redact_pil_image,
    _sanitize_image_bytes,
    _save_clean_image,
)
from .models import (
    BOOK_EDGE_THRESHOLD_PAGES,
    BOOK_HEAD_PAGES,
    BOOK_TAIL_PAGES,
    HARD_SAFETY_PDF_PAGES,
    MAX_OCR_REDACT_PAGES,
    MAX_REDACT_PDF_PAGES,
    PREVIEW_MAX_PAGES,
    TEMPFILE_THRESHOLD_BYTES,
    SanitizeResult,
    _CODE_EXTS,
    _IMAGE_EXTS,
    _LEGACY_OLE_EXTS,
    _MACRO_EXTS,
    _OLE_MAGIC,
    _TEXT_EXTS,
    _UNSUPPORTED_BINARY_EXTS,
    _clean_ext,
    _ext_of,
    _import_pymupdf,
    _import_pytesseract,
    _mime_for,
    _sniff_format,
    build_sanitize_meta,
    pkg_attr,
    select_pages_to_check,
)
from ..extractors.types import is_ole_word_doc
from ..worker_doc_convert import (
    DocConversionError,
    DocConversionOomOrTimeout,
    convert_legacy_doc_to_pdf,
)
from .ooxml_sanitizer import _sanitize_ooxml_bytes, _sanitize_svg_bytes
from .pdf_sanitizer import (
    _detect_hybrid_image_pages,
    _pdf_verify_text,
    _rasterize_and_ocr_pdf_pages,
    _sanitize_pdf_bytes,
)
from .preview_generator import generate_webp_previews
from .text_shield import (
    SanitizeContext,
    _detect_residual_pii,
    _find_changed_token_indices,
    _looks_like_group_code,
    _mask_local_paths,
    _mask_secrets,
    _sanitize_text_strict,
)


def _ensure_meta(
    res: SanitizeResult,
    *,
    default_mode: str,
    converted_from_doc: bool = False,
) -> SanitizeResult:
    if not res.meta:
        eff_mode = "skipped_official" if res.status == "skipped_official" else default_mode
        cats = list(res.residual_pii) if res.residual_pii else ([] if res.redactions_count <= 0 else [eff_mode])
        res.meta = build_sanitize_meta(
            mode=eff_mode,
            redactions_count=res.redactions_count,
            categories=cats,
            residual_pii=res.residual_pii,
            converted_from_doc=converted_from_doc,
        )
    elif converted_from_doc:
        meta = dict(res.meta)
        meta["converted_from_doc"] = True
        if res.status != "skipped_official" and meta.get("mode") != "doc_to_pdf":
            meta.setdefault("sub_mode", meta.get("mode"))
            meta["mode"] = "doc_to_pdf"
        res.meta = meta
    return res


def sanitize_binary(
    data: bytes,
    *,
    filename: str = "",
    mime_type: str = "",
    original_ext: str | None = None,
    title: str = "",
    anonymous: bool = True,
    official_source: bool = False,
    owner_login: str = "",
    repo_name: str = "",
    file_id: int = 0,
) -> SanitizeResult:
    """Точка входа необратимой ПДн-редакции файла."""
    if not data:
        return _ensure_meta(
            SanitizeResult(
                ok=False,
                status="failed",
                clean_bytes=None,
                ext=_clean_ext(_ext_of(filename, original_ext)),
                mime_type=mime_type or "application/octet-stream",
                note="empty_file",
            ),
            default_mode="empty_file",
        )

    raw_ext = _ext_of(filename, original_ext)
    ext = _sniff_format(data, raw_ext)
    clean_ext = _clean_ext(ext)

    if ext in _MACRO_EXTS:
        return _ensure_meta(
            SanitizeResult(
                ok=False,
                status="manual_review",
                clean_bytes=None,
                ext=clean_ext,
                mime_type=mime_type or _mime_for(clean_ext),
                note="macro_or_embedded",
            ),
            default_mode="macro_or_embedded",
        )
    if ext in _LEGACY_OLE_EXTS or data.startswith(_OLE_MAGIC):
        if b"EncryptedPackage" in data[:65536]:
            return _ensure_meta(
                SanitizeResult(
                    ok=False,
                    status="failed",
                    clean_bytes=None,
                    ext=clean_ext,
                    mime_type=mime_type or _mime_for(clean_ext),
                    note="encrypted",
                ),
                default_mode="encrypted",
            )
        if ext == ".doc" and is_ole_word_doc(data, filename):
            try:
                pdf_bytes = pkg_attr("convert_legacy_doc_to_pdf", convert_legacy_doc_to_pdf)(
                    data, file_id=int(file_id or 0)
                )
            except DocConversionOomOrTimeout:
                raise
            except DocConversionError:
                return _ensure_meta(
                    SanitizeResult(
                        ok=False,
                        status="manual_review",
                        clean_bytes=None,
                        ext="doc",
                        mime_type="application/msword",
                        note="doc_legacy",
                    ),
                    default_mode="doc_to_pdf",
                    converted_from_doc=True,
                )
            doc_res = pkg_attr("_sanitize_pdf_bytes", _sanitize_pdf_bytes)(
                pdf_bytes,
                title=title,
                anonymous=anonymous,
                official_source=official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            )
            return _ensure_meta(doc_res, default_mode="doc_to_pdf", converted_from_doc=True)
        return _ensure_meta(
            SanitizeResult(
                ok=False,
                status="manual_review",
                clean_bytes=None,
                ext=clean_ext,
                mime_type=mime_type or _mime_for(clean_ext),
                note="legacy_ole2",
            ),
            default_mode="legacy_ole2",
        )
    if ext in _UNSUPPORTED_BINARY_EXTS:
        return _ensure_meta(
            SanitizeResult(
                ok=False,
                status="manual_review",
                clean_bytes=None,
                ext=clean_ext,
                mime_type=mime_type or _mime_for(clean_ext),
                note="unsupported_binary",
            ),
            default_mode="unsupported_binary",
        )
    if ext == ".zip":
        return _ensure_meta(
            SanitizeResult(
                ok=False,
                status="manual_review",
                clean_bytes=None,
                ext="zip",
                mime_type="application/zip",
                note="archive_requires_unpack",
            ),
            default_mode="archive_requires_unpack",
        )

    if ext == ".pdf":
        return _ensure_meta(
            pkg_attr("_sanitize_pdf_bytes", _sanitize_pdf_bytes)(
                data,
                title=title,
                anonymous=anonymous,
                official_source=official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            ),
            default_mode="vector_pdf",
        )
    if ext in _IMAGE_EXTS:
        return _ensure_meta(
            pkg_attr("_sanitize_image_bytes", _sanitize_image_bytes)(
                data,
                ext,
                anonymous=anonymous,
                official_source=official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            ),
            default_mode="image",
        )
    if ext in (".docx", ".xlsx", ".pptx"):
        return _ensure_meta(
            pkg_attr("_sanitize_ooxml_bytes", _sanitize_ooxml_bytes)(
                data,
                ext,
                title=title,
                anonymous=anonymous,
                official_source=official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            ),
            default_mode="ooxml",
        )
    if ext == ".ipynb":
        return _ensure_meta(
            pkg_attr("_sanitize_ipynb_bytes", _sanitize_ipynb_bytes)(
                data,
                anonymous=anonymous,
                official_source=official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            ),
            default_mode="notebook",
        )
    if ext in _CODE_EXTS or ext == ".tex" or ext in _TEXT_EXTS:
        return _ensure_meta(
            pkg_attr("_sanitize_plain_or_code", _sanitize_plain_or_code)(
                data,
                ext,
                anonymous=anonymous,
                official_source=official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            ),
            default_mode="code",
        )

    return _ensure_meta(
        SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="unsupported_binary",
        ),
        default_mode="unsupported_binary",
    )


class BinarySanitizer:
    """Фасад над `sanitize_binary` и `generate_webp_previews`."""

    @staticmethod
    def sanitize(
        data: bytes,
        *,
        filename: str = "",
        mime_type: str = "",
        original_ext: str | None = None,
        title: str = "",
        anonymous: bool = True,
        official_source: bool = False,
        owner_login: str = "",
        repo_name: str = "",
        file_id: int = 0,
    ) -> SanitizeResult:
        return sanitize_binary(
            data,
            filename=filename,
            mime_type=mime_type,
            original_ext=original_ext,
            title=title,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
            file_id=file_id,
        )

    @staticmethod
    def generate_webp_previews(
        clean_bytes: bytes,
        ext: str,
        *,
        max_pages: int = PREVIEW_MAX_PAGES,
        source_path: str | None = None,
    ) -> list[bytes]:
        return generate_webp_previews(
            clean_bytes, ext, max_pages=max_pages, source_path=source_path
        )


__all__ = [
    "BOOK_EDGE_THRESHOLD_PAGES",
    "BOOK_HEAD_PAGES",
    "BOOK_TAIL_PAGES",
    "BinarySanitizer",
    "DrawingClassification",
    "HARD_SAFETY_PDF_PAGES",
    "MAX_OCR_REDACT_PAGES",
    "MAX_REDACT_PDF_PAGES",
    "PREVIEW_MAX_PAGES",
    "SanitizeResult",
    "TEMPFILE_THRESHOLD_BYTES",
    "WordBox",
    "classify_drawing_page",
    "classify_raster_drawing_page",
    "classify_vector_drawing_page",
    "compute_edge_density",
    "generate_webp_previews",
    "plan_drawing_redactions",
    "sanitize_binary",
    "select_pages_to_check",
    "verify_drawing_explicit_contacts",
    "verify_drawing_words",
]
