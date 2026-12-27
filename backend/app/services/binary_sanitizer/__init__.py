"""Необратимое обезличивание бинарников и генерация WebP-превью (W2-02a, Фаза F.2)."""
from __future__ import annotations

from .code_notebook_sanitizer import (
    _sanitize_code_text,
    _sanitize_ipynb_bytes,
    _sanitize_markdown_with_fences,
    _sanitize_plain_or_code,
)
from .image_redactor import (
    _clean_image_pixels,
    _ocr_group_lines,
    _redact_pil_image,
    _sanitize_image_bytes,
    _save_clean_image,
)
from .models import (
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
    pkg_attr,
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
) -> SanitizeResult:
    """Точка входа необратимой ПДн-редакции файла."""
    if not data:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(_ext_of(filename, original_ext)),
            mime_type=mime_type or "application/octet-stream",
            note="empty_file",
        )

    raw_ext = _ext_of(filename, original_ext)
    ext = _sniff_format(data, raw_ext)
    clean_ext = _clean_ext(ext)

    if ext in _MACRO_EXTS:
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="macro_or_embedded",
        )
    if ext in _LEGACY_OLE_EXTS or data.startswith(_OLE_MAGIC):
        if b"EncryptedPackage" in data[:65536]:
            return SanitizeResult(
                ok=False,
                status="failed",
                clean_bytes=None,
                ext=clean_ext,
                mime_type=mime_type or _mime_for(clean_ext),
                note="encrypted",
            )
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="legacy_ole2",
        )
    if ext in _UNSUPPORTED_BINARY_EXTS:
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="unsupported_binary",
        )
    if ext == ".zip":
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext="zip",
            mime_type="application/zip",
            note="archive_requires_unpack",
        )

    if ext == ".pdf":
        return pkg_attr("_sanitize_pdf_bytes", _sanitize_pdf_bytes)(
            data,
            title=title,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext in _IMAGE_EXTS:
        return pkg_attr("_sanitize_image_bytes", _sanitize_image_bytes)(
            data,
            ext,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext in (".docx", ".xlsx", ".pptx"):
        return pkg_attr("_sanitize_ooxml_bytes", _sanitize_ooxml_bytes)(
            data,
            ext,
            title=title,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext == ".ipynb":
        return pkg_attr("_sanitize_ipynb_bytes", _sanitize_ipynb_bytes)(
            data,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext in _CODE_EXTS or ext == ".tex" or ext in _TEXT_EXTS:
        return pkg_attr("_sanitize_plain_or_code", _sanitize_plain_or_code)(
            data,
            ext,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )

    return SanitizeResult(
        ok=False,
        status="manual_review",
        clean_bytes=None,
        ext=clean_ext,
        mime_type=mime_type or _mime_for(clean_ext),
        note="unsupported_binary",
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
    "BinarySanitizer",
    "MAX_OCR_REDACT_PAGES",
    "MAX_REDACT_PDF_PAGES",
    "PREVIEW_MAX_PAGES",
    "SanitizeResult",
    "TEMPFILE_THRESHOLD_BYTES",
    "generate_webp_previews",
    "sanitize_binary",
]
