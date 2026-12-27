"""Обезличивание изображений и построчная OCR-редакция `BinarySanitizer` (Фаза F.2)."""
from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from .models import (
    OCR_MAX_SIDE,
    OCR_REDACT_PADDING_PX,
    SUBPROCESS_TIMEOUT,
    SanitizeResult,
    _clean_ext,
    _import_pytesseract,
    _mime_for,
    pkg_attr,
)
from .text_shield import (
    SanitizeContext,
    _detect_residual_pii,
    _find_changed_token_indices,
    _sanitize_text_strict,
)


def _clean_image_pixels(image: Image.Image) -> Image.Image:
    """Копирует пиксели в чистый RGB-холст без EXIF/IPTC/XMP/ICC/thumbnails."""
    try:
        transposed = ImageOps.exif_transpose(image)
    except Exception:  # noqa: BLE001
        transposed = image
    if transposed.mode != "RGB":
        transposed = transposed.convert("RGB")
    clean = Image.new("RGB", transposed.size)
    clean.paste(transposed)
    return clean


def _save_clean_image(image: Image.Image, ext: str) -> tuple[bytes, str, str]:
    clean_ext = _clean_ext(ext)
    buf = io.BytesIO()
    if clean_ext in ("jpg", "jpeg"):
        image.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "jpeg", "image/jpeg"
    if clean_ext == "webp":
        image.save(buf, format="WEBP", quality=88, method=4)
        return buf.getvalue(), "webp", "image/webp"
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "png", "image/png"


def _ocr_group_lines(ocr_data: dict[str, list[Any]]) -> list[list[dict[str, Any]]]:
    n = len(ocr_data.get("text") or [])
    grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for i in range(n):
        word = str(ocr_data["text"][i] or "").strip()
        if not word:
            continue
        try:
            conf = float(ocr_data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < 0:
            continue
        key = (
            int(ocr_data["block_num"][i]),
            int(ocr_data["par_num"][i]),
            int(ocr_data["line_num"][i]),
        )
        grouped.setdefault(key, []).append(
            {
                "text": word,
                "left": int(ocr_data["left"][i]),
                "top": int(ocr_data["top"][i]),
                "width": int(ocr_data["width"][i]),
                "height": int(ocr_data["height"][i]),
            }
        )
    lines = list(grouped.values())
    for words in lines:
        words.sort(key=lambda item: (item["left"], item["top"]))
    lines.sort(key=lambda words: (min(w["top"] for w in words), min(w["left"] for w in words)))
    return lines


def _redact_pil_image(
    image: Image.Image,
    *,
    anonymous: bool,
    owner_login: str = "",
    repo_name: str = "",
    context: SanitizeContext | None = None,
) -> tuple[Image.Image, int, list[str]]:
    """Чистит метаданные и (для `anonymous=True`) физически закрашивает ПДн по OCR."""
    clean = _clean_image_pixels(image)
    if not anonymous:
        return clean, 0, []

    pytesseract = pkg_attr("_import_pytesseract", _import_pytesseract)()
    ocr_group_fn = pkg_attr("_ocr_group_lines", _ocr_group_lines)
    sanitize_fn = pkg_attr("_sanitize_text_strict", _sanitize_text_strict)
    changed_fn = pkg_attr("_find_changed_token_indices", _find_changed_token_indices)
    residual_fn = pkg_attr("_detect_residual_pii", _detect_residual_pii)

    redactions = 0
    residual: list[str] = []
    draw = ImageDraw.Draw(clean)

    for attempt in range(2):
        w, h = clean.size
        longest = max(w, h)
        scale = 1.0
        ocr_img = clean.convert("L")
        if longest > OCR_MAX_SIDE:
            scale = OCR_MAX_SIDE / float(longest)
            ocr_img = ocr_img.resize(
                (max(1, int(w * scale)), max(1, int(h * scale))),
                Image.LANCZOS,
            )
        ocr_data = pytesseract.image_to_data(
            ocr_img,
            lang="rus+eng",
            output_type=pytesseract.Output.DICT,
            timeout=SUBPROCESS_TIMEOUT,
        )
        lines = ocr_group_fn(ocr_data)
        lines.sort(key=lambda words: (min(w_i["top"] for w_i in words), min(w_i["left"] for w_i in words)))
        page_ctx = SanitizeContext(
            body_mode=True,
            page_index=(context.page_index if context is not None else 0),
            in_bibliography=(context.in_bibliography if context is not None else False),
        )
        full_lines: list[str] = []
        rects_to_draw: list[tuple[int, int, int, int]] = []
        for words in lines:
            orig_tokens = [item["text"] for item in words]
            line_text = " ".join(orig_tokens)
            full_lines.append(line_text)
            sanitized = sanitize_fn(
                line_text,
                owner_login=owner_login,
                repo_name=repo_name,
                body_mode=True,
                context=page_ctx,
            )
            bad = changed_fn(orig_tokens, sanitized, ocr_fuzzy=True)
            if not bad:
                continue
            runs: list[list[int]] = []
            for idx in bad:
                if runs and idx == runs[-1][-1] + 1:
                    runs[-1].append(idx)
                else:
                    runs.append([idx])
            inv = 1.0 / scale
            for run in runs:
                x0 = min(words[i]["left"] for i in run) * inv - OCR_REDACT_PADDING_PX
                y0 = min(words[i]["top"] for i in run) * inv - OCR_REDACT_PADDING_PX
                x1 = max(words[i]["left"] + words[i]["width"] for i in run) * inv + OCR_REDACT_PADDING_PX
                y1 = max(words[i]["top"] + words[i]["height"] for i in run) * inv + OCR_REDACT_PADDING_PX
                rects_to_draw.append(
                    (max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1)))
                )

        if not rects_to_draw:
            residual = residual_fn(
                "\n".join(full_lines),
                owner_login=owner_login,
                repo_name=repo_name,
                check_ocr_fuzzy=True,
                body_mode=True,
            )
            break

        for rect in rects_to_draw:
            draw.rectangle(rect, fill=(20, 20, 20))
            redactions += 1

        if attempt == 1:
            check_img = clean.convert("L")
            if max(check_img.size) > OCR_MAX_SIDE:
                s = OCR_MAX_SIDE / float(max(check_img.size))
                check_img = check_img.resize(
                    (max(1, int(check_img.size[0] * s)), max(1, int(check_img.size[1] * s))),
                    Image.LANCZOS,
                )
            check_text = pytesseract.image_to_string(
                check_img, lang="rus+eng", timeout=SUBPROCESS_TIMEOUT
            )
            residual = residual_fn(
                check_text,
                owner_login=owner_login,
                repo_name=repo_name,
                check_ocr_fuzzy=True,
                body_mode=True,
            )

    return clean, redactions, residual


def _sanitize_image_bytes(
    data: bytes,
    ext: str,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    redact_fn = pkg_attr("_redact_pil_image", _redact_pil_image)
    try:
        with Image.open(io.BytesIO(data)) as raw_img:
            raw_img.load()
            clean_img, redactions, residual = redact_fn(
                raw_img,
                anonymous=anonymous and not official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            )
    except Exception as exc:  # noqa: BLE001
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(ext),
            mime_type=_mime_for(ext),
            note=f"image_error:{type(exc).__name__}",
        )

    if residual:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(ext),
            mime_type=_mime_for(ext),
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
            pages_count=1,
        )

    out_bytes, out_ext, out_mime = _save_clean_image(clean_img, ext)
    status = "skipped_official" if official_source and not anonymous else "clean"
    return SanitizeResult(
        ok=True,
        status=status,
        clean_bytes=out_bytes,
        ext=out_ext,
        mime_type=out_mime,
        note="",
        residual_pii=[],
        redactions_count=redactions,
        pages_count=1,
    )
